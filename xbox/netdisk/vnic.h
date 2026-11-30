#pragma once

// Stage 1 Virtual NIC: traps title MMIO accesses to 0xFEF00000..0xFEF00FFF via
// IDT[0x0E] (#PF) while netdisk talks to the real nForce NIC through a private
// MmMapIoSpace alias. Keeps titles from resetting the physical NIC or stealing
// rings/IRQs across all XDK builds without binary-patching game code.

#define VNIC_MMIO_VA 0xFEF00000u
#define VNIC_PDE_BASE 0xC0300000u
#define VNIC_PTE_BASE 0xC0000000u

typedef struct {
    uint32_t edi;
    uint32_t esi;
    uint32_t ebp;
    uint32_t esp_dummy;
    uint32_t ebx;
    uint32_t edx;
    uint32_t ecx;
    uint32_t eax;
    uint32_t error_code;
    uint32_t eip;
    uint32_t cs;
    uint32_t eflags;
} vnic_pf_frame_t;

static uint32_t g_vnic_regs[256];
static uint32_t g_vnic_irq_status;
static uint32_t g_vnic_traps;
static uint32_t g_vnic_unknown_ops;
static uint32_t g_vnic_last_unknown_op;
static uint32_t g_vnic_last_unknown_eip;
static uint32_t g_vnic_last_traps_logged;
static bool g_vnic_active;
static bool g_vnic_split_pde;
static uint32_t g_vnic_saved_pde;
static uint32_t g_vnic_saved_pte;
static uint32_t g_vnic_pt_phys;
static uint32_t g_vnic_enable_rc;
uint32_t g_vnic_orig_pf;

void vnic_pf_stub(void);

__asm__(
    ".globl _vnic_pf_stub\n"
    "_vnic_pf_stub:\n"
    "    pushl %eax\n"
    "    movl %cr2, %eax\n"
    "    andl $0xFFFFF000, %eax\n"
    "    cmpl $0xFEF00000, %eax\n"
    "    jne 1f\n"
    "    popl %eax\n"
    "    pushal\n"
    "    movl %cr2, %eax\n"
    "    pushl %eax\n"
    "    leal 4(%esp), %eax\n"
    "    pushl %eax\n"
    "    cld\n"
    "    call _vnic_pf_handler\n"
    "    addl $8, %esp\n"
    "    testl %eax, %eax\n"
    "    jz 2f\n"
    "    popal\n"
    "    addl $4, %esp\n"
    "    iretl\n"
    "2:\n"
    "    popal\n"
    "    jmp *_g_vnic_orig_pf\n"
    "1:\n"
    "    popl %eax\n"
    "    jmp *_g_vnic_orig_pf\n"
);

static uint32_t vnic_reg_read32(uint32_t off)
{
    off &= 0x3FCu;
    switch (off) {
    case NvRegIrqStatus:
        return g_vnic_irq_status;
    case NvRegTransmitterStatus:
    case NvRegReceiverStatus:
        return 0;
    case NvRegTxRxControl: {
        uint32_t v = g_vnic_regs[off >> 2];
        if (v & NVREG_TXRXCTL_DISABLE) {
            return v | NVREG_TXRXCTL_IDLE;
        }
        return v;
    }
    default:
        return g_vnic_regs[off >> 2];
    }
}

static void vnic_reset_regs(void)
{
    memset(g_vnic_regs, 0, sizeof g_vnic_regs);
    g_vnic_irq_status = 0;
    g_vnic_regs[NvRegMacAddrA >> 2] = (uint32_t)netdisk.client_mac[0] | ((uint32_t)netdisk.client_mac[1] << 8) |
                                      ((uint32_t)netdisk.client_mac[2] << 16) | ((uint32_t)netdisk.client_mac[3] << 24);
    g_vnic_regs[NvRegMacAddrB >> 2] = (uint32_t)netdisk.client_mac[4] | ((uint32_t)netdisk.client_mac[5] << 8);
}

static void vnic_reg_write32(uint32_t off, uint32_t val)
{
    off &= 0x3FCu;
    switch (off) {
    case NvRegIrqStatus:
        g_vnic_irq_status &= ~val;
        break;
    case NvRegMIIStatus:
        g_vnic_regs[off >> 2] &= ~val;
        break;
    case NvRegTxRxControl:
        if (val & NVREG_TXRXCTL_RESET) {
            vnic_reset_regs();
            g_vnic_regs[off >> 2] = val;
        } else if (val & NVREG_TXRXCTL_DISABLE) {
            g_vnic_regs[off >> 2] = val | NVREG_TXRXCTL_IDLE;
        } else {
            g_vnic_regs[off >> 2] = val;
        }
        break;
    default:
        g_vnic_regs[off >> 2] = val;
        break;
    }
}

static uint32_t vnic_mmio_read(uint32_t off, uint32_t width)
{
    uint32_t val32 = vnic_reg_read32(off & ~3u);
    uint32_t shift = (off & 3u) * 8u;
    if (width == 1) {
        return (val32 >> shift) & 0xFFu;
    }
    if (width == 2) {
        return (val32 >> shift) & 0xFFFFu;
    }
    return val32;
}

static void vnic_mmio_write(uint32_t off, uint32_t val, uint32_t width)
{
    if (width == 4 && (off & 3u) == 0) {
        vnic_reg_write32(off, val);
        return;
    }
    uint32_t aligned = off & ~3u;
    uint32_t shift = (off & 3u) * 8u;
    uint32_t mask = (width == 1) ? 0xFFu : 0xFFFFu;
    uint32_t cur = vnic_reg_read32(aligned);
    cur = (cur & ~(mask << shift)) | ((val & mask) << shift);
    vnic_reg_write32(aligned, cur);
}

static uint32_t *vnic_reg32_ptr(vnic_pf_frame_t *f, uint8_t reg)
{
    switch (reg & 7u) {
    case 0: return &f->eax;
    case 1: return &f->ecx;
    case 2: return &f->edx;
    case 3: return &f->ebx;
    case 4: return &f->esp_dummy;
    case 5: return &f->ebp;
    case 6: return &f->esi;
    default: return &f->edi;
    }
}

static uint8_t vnic_get_reg8(vnic_pf_frame_t *f, uint8_t reg)
{
    uint32_t v = *vnic_reg32_ptr(f, reg & 3u);
    return (reg & 4u) ? (uint8_t)(v >> 8) : (uint8_t)v;
}

static void vnic_set_reg8(vnic_pf_frame_t *f, uint8_t reg, uint8_t val)
{
    uint32_t *p = vnic_reg32_ptr(f, reg & 3u);
    if (reg & 4u) {
        *p = (*p & ~0xFF00u) | ((uint32_t)val << 8);
    } else {
        *p = (*p & ~0xFFu) | val;
    }
}

static uint32_t vnic_modrm_extra(const uint8_t *modrm_ptr)
{
    uint8_t modrm = modrm_ptr[0];
    uint8_t mod = (modrm >> 6) & 3u;
    uint8_t rm = modrm & 7u;
    uint32_t len = 1; // modrm byte itself
    if (mod == 3) {
        return len;
    }
    if (rm == 4) {
        uint8_t sib = modrm_ptr[1];
        len++; // SIB byte
        if (mod == 0 && (sib & 7u) == 5) {
            len += 4;
        }
    } else if (mod == 0 && rm == 5) {
        len += 4; // disp32
    }
    if (mod == 1) {
        len += 1;
    } else if (mod == 2) {
        len += 4;
    }
    return len;
}

static void vnic_update_logic_flags(vnic_pf_frame_t *f, uint32_t res, uint32_t width)
{
    uint32_t mask = (width == 1) ? 0xFFu : (width == 2) ? 0xFFFFu : 0xFFFFFFFFu;
    uint32_t sign = (width == 1) ? 0x80u : (width == 2) ? 0x8000u : 0x80000000u;
    res &= mask;
    uint32_t fl = f->eflags & ~0x8D5u; // clear OF(0x800), SF(0x80), ZF(0x40), AF(0x10), PF(0x04), CF(0x01)
    if (res == 0) {
        fl |= 0x40u; // ZF
    }
    if (res & sign) {
        fl |= 0x80u; // SF
    }
    uint8_t lo = (uint8_t)res;
    lo ^= lo >> 4;
    lo ^= lo >> 2;
    lo ^= lo >> 1;
    if ((lo & 1u) == 0) {
        fl |= 0x04u; // PF (even parity)
    }
    f->eflags = fl;
}

uint32_t __cdecl vnic_pf_handler(vnic_pf_frame_t *f, uint32_t cr2)
{
    g_vnic_traps++;
    uint32_t off = cr2 & 0xFFFu;
    const uint8_t *ip = (const uint8_t *)f->eip;
    uint32_t len = 0;
    uint32_t width = 4;

    // Skip optional prefixes (0x66 operand-size, 0xF0 lock, segment overrides).
    for (int i = 0; i < 4; i++) {
        uint8_t b = ip[len];
        if (b == 0x66u) {
            width = 2;
            len++;
        } else if (b == 0xF0u || b == 0x2Eu || b == 0x3Eu || b == 0x26u || b == 0x36u) {
            len++;
        } else {
            break;
        }
    }

    uint8_t op = ip[len++];
    switch (op) {
    case 0xA0u: // mov al, [moffs32]
        vnic_set_reg8(f, 0, (uint8_t)vnic_mmio_read(off, 1));
        len += 4;
        break;
    case 0xA1u: // mov eax/ax, [moffs32]
        if (width == 2) {
            f->eax = (f->eax & ~0xFFFFu) | vnic_mmio_read(off, 2);
        } else {
            f->eax = vnic_mmio_read(off, 4);
        }
        len += 4;
        break;
    case 0xA2u: // mov [moffs32], al
        vnic_mmio_write(off, f->eax & 0xFFu, 1);
        len += 4;
        break;
    case 0xA3u: // mov [moffs32], eax/ax
        vnic_mmio_write(off, f->eax, width);
        len += 4;
        break;
    case 0x8Au: { // mov r8, [rm]
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        vnic_set_reg8(f, reg, (uint8_t)vnic_mmio_read(off, 1));
        break;
    }
    case 0x8Bu: { // mov r32/r16, [rm]
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t *dst = vnic_reg32_ptr(f, reg);
        uint32_t val = vnic_mmio_read(off, width);
        *dst = (width == 2) ? ((*dst & ~0xFFFFu) | val) : val;
        break;
    }
    case 0x88u: { // mov [rm], r8
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        vnic_mmio_write(off, vnic_get_reg8(f, reg), 1);
        break;
    }
    case 0x89u: { // mov [rm], r32/r16
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        vnic_mmio_write(off, *vnic_reg32_ptr(f, reg), width);
        break;
    }
    case 0xC6u: { // mov byte [rm], imm8
        len += vnic_modrm_extra(&ip[len]);
        vnic_mmio_write(off, ip[len], 1);
        len += 1;
        break;
    }
    case 0xC7u: { // mov dword/word [rm], imm
        len += vnic_modrm_extra(&ip[len]);
        uint32_t imm = (width == 2) ? (uint32_t)(ip[len] | (ip[len + 1] << 8)) : get_le32(&ip[len]);
        vnic_mmio_write(off, imm, width);
        len += width;
        break;
    }
    case 0x80u: { // alu byte [rm], imm8
        uint8_t sub = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t imm = ip[len++];
        uint32_t cur = vnic_mmio_read(off, 1);
        uint32_t res = cur;
        if (sub == 1) res = cur | imm;
        else if (sub == 4) res = cur & imm;
        else if (sub == 6) res = cur ^ imm;
        else goto unknown;
        vnic_mmio_write(off, res, 1);
        vnic_update_logic_flags(f, res, 1);
        break;
    }
    case 0x81u:
    case 0x83u: { // alu dword/word [rm], imm32 / sign-ext imm8
        uint8_t sub = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t imm;
        if (op == 0x83u) {
            imm = (uint32_t)(int32_t)(int8_t)ip[len++];
        } else if (width == 2) {
            imm = (uint32_t)(ip[len] | (ip[len + 1] << 8));
            len += 2;
        } else {
            imm = get_le32(&ip[len]);
            len += 4;
        }
        uint32_t cur = vnic_mmio_read(off, width);
        uint32_t res = cur;
        if (sub == 1) res = cur | imm;
        else if (sub == 4) res = cur & imm;
        else if (sub == 6) res = cur ^ imm;
        else goto unknown;
        vnic_mmio_write(off, res, width);
        vnic_update_logic_flags(f, res, width);
        break;
    }
    case 0xF6u: { // test byte [rm], imm8
        uint8_t sub = (ip[len] >> 3) & 7u;
        if (sub > 1) goto unknown;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t imm = ip[len++];
        uint32_t cur = vnic_mmio_read(off, 1);
        vnic_update_logic_flags(f, cur & imm, 1);
        break;
    }
    case 0xF7u: { // test dword/word [rm], imm
        uint8_t sub = (ip[len] >> 3) & 7u;
        if (sub > 1) goto unknown;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t imm = (width == 2) ? (uint32_t)(ip[len] | (ip[len + 1] << 8)) : get_le32(&ip[len]);
        len += width;
        uint32_t cur = vnic_mmio_read(off, width);
        vnic_update_logic_flags(f, cur & imm, width);
        break;
    }
    case 0x84u: { // test byte [rm], r8
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        vnic_update_logic_flags(f, vnic_mmio_read(off, 1) & vnic_get_reg8(f, reg), 1);
        break;
    }
    case 0x85u: { // test dword/word [rm], r32/r16
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        vnic_update_logic_flags(f, vnic_mmio_read(off, width) & *vnic_reg32_ptr(f, reg), width);
        break;
    }
    case 0x08u: // or byte [rm], r8
    case 0x20u: // and byte [rm], r8
    case 0x30u: { // xor byte [rm], r8
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t cur = vnic_mmio_read(off, 1);
        uint32_t src = vnic_get_reg8(f, reg);
        uint32_t res = (op == 0x08u) ? (cur | src) : (op == 0x20u) ? (cur & src) : (cur ^ src);
        vnic_mmio_write(off, res, 1);
        vnic_update_logic_flags(f, res, 1);
        break;
    }
    case 0x0Au: // or r8, byte [rm]
    case 0x22u: // and r8, byte [rm]
    case 0x32u: { // xor r8, byte [rm]
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t cur = vnic_get_reg8(f, reg);
        uint32_t val = vnic_mmio_read(off, 1);
        uint32_t res = (op == 0x0Au) ? (cur | val) : (op == 0x22u) ? (cur & val) : (cur ^ val);
        vnic_set_reg8(f, reg, (uint8_t)res);
        vnic_update_logic_flags(f, res, 1);
        break;
    }
    case 0x09u: // or [rm], r
    case 0x21u: // and [rm], r
    case 0x31u: { // xor [rm], r
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t cur = vnic_mmio_read(off, width);
        uint32_t src = *vnic_reg32_ptr(f, reg);
        uint32_t res = (op == 0x09u) ? (cur | src) : (op == 0x21u) ? (cur & src) : (cur ^ src);
        vnic_mmio_write(off, res, width);
        vnic_update_logic_flags(f, res, width);
        break;
    }
    case 0x0Bu: // or r, [rm]
    case 0x23u: // and r, [rm]
    case 0x33u: { // xor r, [rm]
        uint8_t reg = (ip[len] >> 3) & 7u;
        len += vnic_modrm_extra(&ip[len]);
        uint32_t *dst = vnic_reg32_ptr(f, reg);
        uint32_t val = vnic_mmio_read(off, width);
        uint32_t res = (op == 0x0Bu) ? (*dst | val) : (op == 0x23u) ? (*dst & val) : (*dst ^ val);
        *dst = (width == 2) ? ((*dst & ~0xFFFFu) | (res & 0xFFFFu)) : res;
        vnic_update_logic_flags(f, res, width);
        break;
    }
    case 0x0Fu: {
        uint8_t op2 = ip[len++];
        if (op2 == 0xB6u || op2 == 0xB7u) { // movzx r32, byte/word [rm]
            uint8_t reg = (ip[len] >> 3) & 7u;
            len += vnic_modrm_extra(&ip[len]);
            *vnic_reg32_ptr(f, reg) = vnic_mmio_read(off, op2 == 0xB6u ? 1 : 2);
            break;
        }
        goto unknown;
    }
    default:
        goto unknown;
    }

    f->eip += len;
    return 1;

unknown:
    g_vnic_unknown_ops++;
    g_vnic_last_unknown_op = get_le32(ip);
    g_vnic_last_unknown_eip = f->eip;
    return 0;
}

static void vnic_set_idt_pf(uint32_t handler)
{
    struct __attribute__((packed)) {
        uint16_t limit;
        uint32_t base;
    } idtr = {0, 0};
    __asm__ volatile("sidt %0" : "=m"(idtr));
    uint8_t *gate = (uint8_t *)(idtr.base + 0x0Eu * 8u);
    uint8_t desc[8];
    memcpy(desc, gate, 8);
    desc[0] = (uint8_t)(handler & 0xFFu);
    desc[1] = (uint8_t)((handler >> 8) & 0xFFu);
    desc[6] = (uint8_t)((handler >> 16) & 0xFFu);
    desc[7] = (uint8_t)((handler >> 24) & 0xFFu);
    store_page(gate, desc, 8);
}

static uint32_t vnic_get_idt_pf(void)
{
    struct __attribute__((packed)) {
        uint16_t limit;
        uint32_t base;
    } idtr = {0, 0};
    __asm__ volatile("sidt %0" : "=m"(idtr));
    const uint8_t *gate = (const uint8_t *)(idtr.base + 0x0Eu * 8u);
    return (uint32_t)gate[0] | ((uint32_t)gate[1] << 8) | ((uint32_t)gate[6] << 16) | ((uint32_t)gate[7] << 24);
}

static void vnic_flush_tlb(void)
{
    uint32_t cr4, cr3;
    __asm__ volatile("invlpg (%0)" :: "r"(VNIC_MMIO_VA) : "memory");
    __asm__ volatile("mov %%cr4, %0" : "=r"(cr4) :: "memory");
    if (cr4 & 0x80u) {
        // Toggle CR4.PGE to also evict any Global 4 MiB TLB entries.
        __asm__ volatile("mov %0, %%cr4\n mov %1, %%cr4" :: "r"(cr4 & ~0x80u), "r"(cr4) : "memory");
    } else {
        __asm__ volatile("mov %%cr3, %0\n mov %0, %%cr3" : "=r"(cr3) :: "memory");
    }
}

static void vnic_trap_enable(bool enable)
{
    if (enable == g_vnic_active) {
        return;
    }
    volatile uint32_t *pde_ptr = (volatile uint32_t *)(VNIC_PDE_BASE + (VNIC_MMIO_VA >> 22) * 4u);
    volatile uint32_t *pte_ptr = (volatile uint32_t *)(VNIC_PTE_BASE + (VNIC_MMIO_VA >> 12) * 4u);

    if (enable) {
        if (!g_real_nic) {
            g_vnic_enable_rc = 1;
            return;
        }
        if (((uint32_t)g_real_nic & ~0xFFFu) == VNIC_MMIO_VA) {
            g_vnic_enable_rc = 2;
            return;
        }
        vnic_reset_regs();
        g_vnic_traps = 0;
        g_vnic_unknown_ops = 0;
        g_vnic_last_unknown_op = 0;
        g_vnic_last_unknown_eip = 0;
        g_vnic_last_traps_logged = 0;

        // Precompute PT physical address and install IDT[0x0E] before cli/unmap
        // so store_page (MmMapIoSpace) runs at normal IRQL with IF=1.
        uint32_t pt_phys = MmGetPhysicalAddress(g_vnic_pt);
        g_vnic_pt_phys = pt_phys;
        if (pt_phys & 0xFFFu) {
            g_vnic_enable_rc = 3;
            return;
        }
        g_vnic_orig_pf = vnic_get_idt_pf();
        vnic_set_idt_pf((uint32_t)vnic_pf_stub);

        uint32_t eflags;
        __asm__ volatile("pushfl; popl %0; cli" : "=r"(eflags) :: "memory");
        uint32_t pde = *pde_ptr;
        g_vnic_saved_pde = pde;
        if (pde & 0x80u) {
            // 4 MiB PSE large page covering 0xFEC00000..0xFEFFFFFF: split into 1024 4 KiB
            // identity UC pages so USB OHCI (0xFED00000) stays mapped while 0xFEF00000 traps.
            uint32_t base_phys = pde & 0xFFC00000u;
            uint32_t flags = (pde & 0x07Fu) | 0x01Bu; // Present | RW | PWT | PCD
            uint32_t skip = (VNIC_MMIO_VA >> 12) & 0x3FFu;
            for (uint32_t i = 0; i < 1024u; i++) {
                g_vnic_pt[i] = (i == skip) ? 0u : ((base_phys + (i << 12)) | flags);
            }
            *pde_ptr = (pt_phys & ~0xFFFu) | 0x063u;
            g_vnic_split_pde = true;
            vnic_flush_tlb();
            g_vnic_active = true;
            g_vnic_enable_rc = 10;
        } else if (pde & 1u) {
            g_vnic_saved_pte = *pte_ptr;
            *pte_ptr = 0u;
            g_vnic_split_pde = false;
            __asm__ volatile("invlpg (%0)" :: "r"(VNIC_MMIO_VA) : "memory");
            g_vnic_active = true;
            g_vnic_enable_rc = 11;
        } else {
            g_vnic_enable_rc = 4;
        }
        if (eflags & 0x200u) {
            __asm__ volatile("sti" ::: "memory");
        }
    } else {
        uint32_t eflags;
        __asm__ volatile("pushfl; popl %0; cli" : "=r"(eflags) :: "memory");
        if (g_vnic_split_pde) {
            *pde_ptr = g_vnic_saved_pde;
            vnic_flush_tlb();
        } else if (*pde_ptr & 1u) {
            *pte_ptr = g_vnic_saved_pte;
            __asm__ volatile("invlpg (%0)" :: "r"(VNIC_MMIO_VA) : "memory");
        }
        g_vnic_active = false;
        if (eflags & 0x200u) {
            __asm__ volatile("sti" ::: "memory");
        }
        if (g_vnic_orig_pf) {
            vnic_set_idt_pf(g_vnic_orig_pf);
        }
    }
}
