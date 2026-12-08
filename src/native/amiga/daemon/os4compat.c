/* AmigaOS 4 native build of amigentd: interfaces by library base, see os4compat.h. */
#ifdef __amigaos4__

#undef __USE_INLINE__  /* IExec-> spelled out below */
#include <proto/exec.h>
#include <exec/memory.h>
#include "os4compat.h"
#undef CloseLibrary

#define OS4_IFACES 64

static struct {
    struct Library *base;
    struct Interface *iface;
} os4_if[OS4_IFACES];

/* The "main" interface of base, fetched once; NULL for a NULL base. Every
 * caller goes on to call through it, so a failure here is fatal. */
APTR os4_iface(struct Library *base)
{
    struct Interface *iface = NULL;
    LONG k, free = -1;

    if (!base)
        return NULL;
    IExec->Forbid();
    for (k = 0; k < OS4_IFACES; k++) {
        if (os4_if[k].base == base) {
            iface = os4_if[k].iface;
            break;
        }
        if (!os4_if[k].base && free < 0)
            free = k;
    }
    IExec->Permit();
    if (iface)
        return iface;
    /* GetInterface may wait: outside Forbid. Two processes can race for the
     * same base (never in amigentd: each opens its own); the loser drops its copy. */
    iface = IExec->GetInterface(base, "main", 1, NULL);
    if (!iface)
        IExec->Alert(AT_DeadEnd | AG_OpenLib);
    IExec->Forbid();
    for (k = 0; k < OS4_IFACES; k++)
        if (os4_if[k].base == base) {
            struct Interface *had = os4_if[k].iface;
            IExec->Permit();
            IExec->DropInterface(iface);
            return had;
        }
    for (free = -1, k = 0; k < OS4_IFACES && free < 0; k++)
        if (!os4_if[k].base)
            free = k;
    if (free >= 0) {
        os4_if[free].base = base;
        os4_if[free].iface = iface;
    } else
        IExec->Alert(AT_DeadEnd | AG_NoMemory);
    IExec->Permit();
    return iface;
}

/* Whether the user-mode reads of at..at+n-1 can't fault. TypeOfMem() is no
 * test for that on AmigaOS 4: it says MEMF_ANY for any address inside a memory
 * region, mapped or not, and amigentd's guesses at pointers (a WBStartup on a
 * stack, an id string) then hit a page that is not there: DSI, Grim Reaper.
 * The MMU knows; a page is checked once per call. */
BOOL os4_readable(ULONG at, ULONG n)
{
    static struct MMUIFace *mmu;
    ULONG page, last;

    if (!n || at + n - 1 < at)
        return FALSE;
    if (!mmu && !(mmu = (struct MMUIFace *)IExec->GetInterface((struct Library *)SysBase, "mmu", 1, NULL)))
        return FALSE;
    last = (at + n - 1) & ~4095UL;
    for (page = at & ~4095UL;; page += 4096) {
        ULONG attr = mmu->GetMemoryAttrs((APTR)page, 0);

        if ((attr & MEMATTRF_NOT_MAPPED) || (attr & MEMATTRF_RW_MASK) == MEMATTRF_SUPER_RW)
            return FALSE;
        if (page == last)
            return TRUE;
    }
}

void os4_close_library(struct Library *base)
{
    struct Interface *iface = NULL;
    LONG k;

    if (!base)
        return;
    IExec->Forbid();
    for (k = 0; k < OS4_IFACES; k++)
        if (os4_if[k].base == base) {
            iface = os4_if[k].iface;
            os4_if[k].base = NULL;
            os4_if[k].iface = NULL;
            break;
        }
    IExec->Permit();
    if (iface)
        IExec->DropInterface(iface);
    IExec->CloseLibrary(base);
}

#endif
